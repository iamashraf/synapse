"""Purge: destroy a withdrawn document at every provider that can, and prove it (contract rev 8 proposal).

request() runs in a console action: it reads each provider's record hash, writes the ledger rows (durable), hollows the local file and answers the caller. It
never waits for a provider to finish. tick() runs on a timer and after a request: it sends the purge with the same request id until a GET shows every store at
least hidden, follows the stores to erased, and checks every purged id on every provider for a return (a restore from a backup). One provider down holds
nobody else. A provider without `supports.purge`, or without a purge client, is listed as a manual step and never sent anything."""
import asyncio
import concurrent.futures
import logging
import time

from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.docstore import DocRefused, DocStore
from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.ingest_wire import RemoteDoc
from synapse.knowledge.ground.purge_client import PurgeClient
from synapse.knowledge.ground.purge_wire import REASONS, Receipt
from synapse.knowledge.ground.router import RemoteProvider
from synapse.knowledge.sync.engine import SyncEngine
from synapse.knowledge.sync.outbox import SYNCED
from synapse.knowledge.sync.purge_ledger import COMPLETE, FAILED, HOST, NOT_HELD, PENDING, VERIFIED, PurgeLedger, Row
from synapse.knowledge.sync.purge_local import count_answers, hollow, scrub_answers

log = logging.getLogger("synapse.knowledge.sync")
INTERVAL_S = 30.0
REAPPEAR_S = 300.0   # a purged id is read back at a provider this often. shortcut: one GET per purged id and provider; past a few hundred ids, read the list instead
RETRY_FAILED_S = 3600.0   # a refusal is tried again in an hour, in case the provider's rules changed; a person is told by the failed row
UNSEEN_SHA = "0" * 64
RECHECK_S = 60.0   # a provider that answers current_edition has the id live again (a restore): the reconciler's withdraw goes first, then the purge
BACKOFF_CAP_S = 300.0
INLINE_BUDGET_S = 3.0
OVERDUE_DAYS = (None, 30)   # the provider's own purge_complete_days, then the month an erasure request is allowed


class PurgeRefused(Exception):
    """.code is a fixed word the route answers with."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def supports_purge(p: RemoteProvider) -> bool:
    supports = p.caps.get("supports")
    return isinstance(supports, dict) and supports.get("purge") is True


def _limit(p: RemoteProvider, key: str) -> int | None:
    limits = p.caps.get("limits")
    v = limits.get(key) if isinstance(limits, dict) else None
    return v if type(v) is int and v >= 0 else None


class PurgeEngine:
    def __init__(self, store: DocStore, sync: SyncEngine, clients: dict[str, PurgeClient], ledger: PurgeLedger, answers: AnswerLog | None = None, *,
                 clock=time.time, interval_s: float = INTERVAL_S, inline_budget_s: float = INLINE_BUDGET_S):
        self.store, self.sync, self.clients, self.ledger, self.answers = store, sync, clients, ledger, answers
        self.clock, self.interval_s, self.inline_budget_s = clock, interval_s, inline_budget_s
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="doc-purge")
        self._alerted: set[tuple] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None

    @classmethod
    def open(cls, store: DocStore, sync: SyncEngine, clients: dict[str, PurgeClient], answers: AnswerLog | None = None) -> "PurgeEngine":
        return cls(store, sync, clients, PurgeLedger(store.approved.parent / "sync" / "purge.db"), answers)

    def purged(self, doc_id: str) -> bool:
        return self.ledger.purged(doc_id)

    def _split(self, want) -> tuple[list[RemoteProvider], list[str]]:
        """The providers of the document's routes that a purge goes to, and the names of those that need a manual step."""
        chain = self.sync.chain(want)
        targets = [p for p in chain if p.name in self.clients and supports_purge(p)]
        return targets, [p.name for p in chain if p not in targets]

    def _targets(self, doc_id: str) -> tuple[list[RemoteProvider], list[str]]:
        """The providers a purge goes to, and the names of those that need a manual step. The document must be withdrawn here, and every target must hold the withdrawal confirmed."""
        try:
            status = self.store.get(doc_id)
        except DocRefused:
            raise PurgeRefused("not_found") from None
        if status["status"] != "withdrawn":
            raise PurgeRefused("current" if status["status"] == "approved" else "not_withdrawn")
        want = self.sync.snapshot().get(doc_id)
        if want is None or want.op != "delete":
            raise PurgeRefused("not_withdrawn")
        targets, manual = self._split(want)
        for p in targets:
            row = self.sync.outbox.get(doc_id, p.name)
            if not (row and row.state == SYNCED and row.op == "delete"):
                raise PurgeRefused("withdraw_pending")
        return targets, manual

    def _read(self, p: RemoteProvider, doc_id: str) -> tuple[str, str]:
        """(the record hash to send, the row's first state) for one target. A provider that cannot be read stops the request before anything local changes."""
        try:
            held = self.clients[p.name].state(doc_id)
        except IngestError:
            raise PurgeRefused("provider_unreachable") from None
        if held is None:
            return UNSEEN_SHA, PENDING   # a provider that never saw the id still takes a tombstone, so a late PUT cannot land
        if isinstance(held, Receipt):
            return "", COMPLETE if held.complete else VERIFIED
        if held.state != "withdrawn":
            raise PurgeRefused("not_withdrawn_remote")
        if not held.record_sha256:
            raise PurgeRefused("no_record_hash")
        return held.record_sha256, PENDING

    def dry_run(self, doc_id: str, reason: str) -> dict:
        """What a purge would remove, per provider and at the host. Changes nothing anywhere."""
        if reason not in REASONS:
            raise PurgeRefused("invalid")
        if self.ledger.purged(doc_id):
            raise PurgeRefused("already_purged")
        targets, manual = self._targets(doc_id)
        out = []
        for p in targets:
            sha, state = self._read(p, doc_id)
            entry = {"provider": p.name, "state": state, "purge_complete_days": _limit(p, "purge_complete_days")}
            if state == PENDING:
                try:
                    dry = self.clients[p.name].purge(doc_id, purge_request_id=f"dry-{int(self.clock() * 1000):x}", expected_record_sha256=sha, reason=reason, dry_run=True,
                                                     audit_id="dry-run", approved_by="dry-run").dry
                    entry |= {"artifacts": [{"store": s, "count": n} for s, n in dry.artifacts], "editions": list(dry.editions),
                              "caches": [{"store": s, "count": n} for s, n in dry.caches], "backup_retention_days": dry.backup_retention_days}
                except IngestError as e:
                    entry["error"] = e.code
            out.append(entry)
        return {"id": doc_id, "ready": all("error" not in e for e in out), "providers": out, "manual": manual,
                "host": {"files": 1, "answers": count_answers(self.answers, doc_id), "answers_scrubbed": reason == "erasure"}}

    def request(self, doc_id: str, request_id: str, reason: str, approved_by: str, audit_id: str) -> dict:
        """The real purge. The same request id again changes nothing and returns the same status."""
        if reason not in REASONS:
            raise PurgeRefused("invalid")
        if known := self.ledger.rows(request_id=request_id):
            if known[0].doc_id != doc_id:
                raise PurgeRefused("request_id_used")
        else:
            if self.ledger.purged(doc_id):
                raise PurgeRefused("already_purged")
            targets, _ = self._targets(doc_id)
            self.ledger.add(doc_id, request_id, reason, approved_by, audit_id, {p.name: self._read(p, doc_id) for p in targets})
        with self.store.lock:
            hollow(self.store, doc_id)
        if reason == "erasure":
            scrub_answers(self.answers, doc_id)
        self.kick()
        self.attempt()
        return self.status(doc_id)

    def status(self, doc_id: str) -> dict:
        rows = self.ledger.rows(doc_id=doc_id)
        want = self.sync.snapshot().get(doc_id)
        host = next((r for r in rows if r.provider == HOST), None)
        return {"id": doc_id, "purged": host is not None, "purge_request_id": host.purge_request_id if host else None, "reason": host.reason if host else None,
                "purged_at": self.ledger.purged_at().get(doc_id),
                "providers": [{"provider": r.provider, "state": r.state, "code": r.code or None, "stores": r.stores, "backups_expire_on": r.backups_expire_on or None}
                              for r in rows if r.provider != HOST],
                "manual": self._split(want)[1] if want else []}

    def attempt(self) -> None:
        """One try at every provider with work, for at most inline_budget_s. A slow provider is left to the timer."""
        future = self._pool.submit(self.tick)
        try:
            future.result(timeout=self.inline_budget_s)
        except concurrent.futures.TimeoutError:
            log.info("document.purge inline attempt over %.1f s: left to the timer", self.inline_budget_s)

    def tick(self) -> None:
        """One pass: finish any hollowing a crash left, then every row that is due, by provider. Never raises for a provider's answer."""
        self._ensure_hollow()
        for name, client in self.clients.items():
            p = self.sync.router.providers.get(name)
            if p is None or not supports_purge(p):
                continue
            for row in self.ledger.rows(provider=name):
                try:
                    self._advance(p, client, row)
                except IngestError as e:
                    self._error(row, e)
                except Exception as e:  # noqa: BLE001 - a bug here must not stop the other providers' rows
                    log.error("document.purge pass failed provider=%s type=%s", name, type(e).__name__)
            for row in self.ledger.rows(provider=name):
                self._overdue(p, row)

    def _ensure_hollow(self) -> None:
        """The ledger is written before the file is hollowed, so a crash between them leaves the text on disk: every pass hollows again (a no-op when done)."""
        for doc_id in self.ledger.purged_ids():
            try:
                with self.store.lock:
                    hollow(self.store, doc_id)
            except (OSError, ValueError):
                log.error("document.purge hollow failed type=file")

    def _error(self, row: Row, e: IngestError) -> None:
        now = self.clock()
        if e.code == "tombstone_limit":
            log.error("document.purge provider=%s id=%s result=tombstone_limit: the provider cannot take another tombstone", row.provider, row.doc_id)
        if e.kind == "document" or e.code == "tombstone_limit":
            self.ledger.update(row, FAILED, e.code, next_at=now + (RECHECK_S if e.code == "current_edition" else RETRY_FAILED_S), attempts=True)
        else:
            if e.kind == "credential" and (row.provider, "credential") not in self._alerted:
                self._alerted.add((row.provider, "credential"))
                log.error("document.purge provider=%s refused our purge credentials code=%s: purges wait until this is fixed", row.provider, e.code)
            self.ledger.update(row, PENDING if row.state in (PENDING, FAILED) else row.state, e.code,
                               next_at=now + min(BACKOFF_CAP_S, 2.0 ** row.attempts, e.retry_after_s or BACKOFF_CAP_S), attempts=True)
        log.info("document.purge provider=%s id=%s result=retry code=%s", row.provider, row.doc_id, e.code)

    def _advance(self, p: RemoteProvider, client: PurgeClient, row: Row) -> None:
        now = self.clock()
        if row.state == NOT_HELD or row.next_at > now:
            return
        if row.state in (PENDING, FAILED):
            res = client.purge(row.doc_id, purge_request_id=row.purge_request_id, expected_record_sha256=row.expected_sha, reason=row.reason, dry_run=False,
                               audit_id=row.audit_id, approved_by=row.approved_by)
            self._record(p, row, res.receipt)
        elif row.state == VERIFIED or now - row.checked_at >= REAPPEAR_S:
            self._verify(p, client, row)

    def _record(self, p: RemoteProvider, row: Row, receipt: Receipt) -> None:
        p.index_version = receipt.index_version   # the read cache keys on it: the purged text leaves it now
        state = COMPLETE if receipt.complete else VERIFIED if receipt.verified else PENDING
        self.ledger.update(row, state, "", next_at=self.clock() + (0 if state != COMPLETE else REAPPEAR_S), checked=True, receipt=receipt)
        log.info("document.purge provider=%s id=%s result=%s index_version=%s", p.name, row.doc_id, state, receipt.index_version)

    def _verify(self, p: RemoteProvider, client: PurgeClient, row: Row) -> None:
        held = client.state(row.doc_id)
        if isinstance(held, Receipt):
            if held.stores != tuple(sorted(row.stores.items())) or row.state != COMPLETE:
                self._record(p, row, held)
            else:
                self.ledger.update(row, COMPLETE, "", next_at=self.clock() + REAPPEAR_S, checked=True)
        elif isinstance(held, RemoteDoc):   # a purged id answers 200: a restore from a backup brought it back
            log.error("document.purge provider=%s id=%s result=reappeared state=%s: purging again", p.name, row.doc_id, held.state)
            self.ledger.update(row, PENDING, "reappeared", next_at=self.clock() + RECHECK_S, attempts=True, event="reappeared")
        else:
            self.ledger.update(row, FAILED, "unknown_after_purge", next_at=self.clock() + RETRY_FAILED_S, attempts=True)

    def _overdue(self, p: RemoteProvider, row: Row) -> None:
        """An alarm, once, when a purge is not complete past the provider's own window and again at 30 days."""
        if row.state == COMPLETE:
            return
        age_days = (self.clock() - row.requested_at) / 86400
        for days in (_limit(p, "purge_complete_days"), 30):
            if days is not None and age_days > days and (row.purge_request_id, row.provider, days) not in self._alerted:
                self._alerted.add((row.purge_request_id, row.provider, days))
                log.error("document.purge provider=%s id=%s result=overdue days=%d: the purge is not complete", p.name, row.doc_id, days)
                self.ledger.note(row, "overdue")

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
        self._pool.shutdown(wait=False, cancel_futures=True)
        self.ledger.close()
