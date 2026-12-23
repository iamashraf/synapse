"""Sends one wanted document to one provider and records what came of it. One attempt, no loop: the engine decides when to come back.

Every outcome is one fixed code and one log line with ids, a hash prefix and index versions: never text, a title, a label or a token.
A 409 is never taken as done: the document is read back and compared. A tombstone under an id Synapse wants is a conflict for a person."""
import logging
import random
import time

from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.ingest_wire import MAX_SUPERSEDES, RemoteDoc
from synapse.knowledge.ground.router import RemoteProvider
from synapse.knowledge.sync.desired import Want
from synapse.knowledge.sync.outbox import (
    FAILED,
    PENDING_CODE,
    TIMEOUT_CODE,
    WAITING_CODE,
    WAITING_TIMEOUT_CODE,
    Outbox,
)
from synapse.knowledge.sync.plan import Action

log = logging.getLogger("synapse.knowledge.sync")
BACKOFF_CAP_S = 300.0
RETRY_DOCUMENT_S = 3600.0   # a refused document is tried again in an hour, in case the provider's rules changed
CREDENTIAL_PAUSE_S = 60.0   # a 401 or 403 pauses the provider's writes this long (one alert per episode), then one probe goes through
PENDING_MAX_S = 900.0   # an async provider that has not finished a record in this long has failed it
HASH_SHOWN = 16
CONFLICTS = frozenset({"withdrawn", "purged"})   # a document refused because its id is dead at the provider: a person decides


def backoff(attempts: int, rng: random.Random, retry_after_s: float = 0.0) -> float:
    """The wait before the next try: the provider's Retry-After at least, else 2^attempts seconds to a cap, with jitter."""
    return max(retry_after_s, min(BACKOFF_CAP_S, 2.0 ** attempts) * rng.uniform(1.0, 1.25))


class Sender:
    def __init__(self, outbox: Outbox, clock=time.time, rng: random.Random | None = None):
        self.outbox, self.clock = outbox, clock
        self.rng = rng or random.Random()   # nosec B311 - backoff jitter, not a secret
        self._alerted: set[str] = set()   # providers whose credential fault was already reported

    def _line(self, p: RemoteProvider, want: Want, op: str, result: str, code: str = "-", before: str = "-", after: str = "-") -> None:
        log.info("document.sync provider=%s id=%s op=%s sha=%s result=%s code=%s index_version=%s>%s", p.name, want.id, op,
                 (want.fingerprint or "-")[:HASH_SHOWN], result, code, before, after)

    def backoff(self, attempts: int, retry_after_s: float = 0.0) -> float:
        return backoff(attempts, self.rng, retry_after_s)

    def fault(self, p: RemoteProvider, e: IngestError) -> None:
        """What a failed write call means for the provider as a whole: credentials pause its writes and are reported once; the rest feed its write breaker."""
        if e.kind == "credential":
            p.write_breaker.trip(CREDENTIAL_PAUSE_S)
            if p.name not in self._alerted:
                self._alerted.add(p.name)
                log.error("ground provider=%s ingest refused our write credentials code=%s: its documents wait until this is fixed", p.name, e.code)
        elif e.kind == "transient":
            p.write_breaker.trip(e.retry_after_s) if e.retry_after_s else p.write_breaker.failure()

    def send(self, p: RemoteProvider, want: Want, action: Action) -> str:
        """Returns the record's new state: synced, pending, failed or conflict. Never raises for a provider's answer."""
        if not p.write_breaker.allow():
            return "pending"   # skipped, not failed: the row keeps its backoff
        before = p.index_version or "-"
        try:
            if action.op == "put":
                state = self._put(p, want, action.revision, before)
            else:
                state = self._delete(p, want, action.op == "unroute", before)
        except IngestError as e:
            state = self._failed(p, want, action, e)
        if state == "synced":
            p.write_breaker.success()
            self._alerted.discard(p.name)
        return state

    def _supersedes_limit(self, p: RemoteProvider) -> int:
        limits = p.caps.get("limits")
        top = limits.get("max_supersedes") if isinstance(limits, dict) else None
        return top if type(top) is int and 0 <= top < MAX_SUPERSEDES else MAX_SUPERSEDES   # 0 is a limit: every edition with a replaced id fails

    def _put(self, p: RemoteProvider, want: Want, revision: int | None, before: str, resolved: bool = False) -> str:
        if len(want.doc.supersedes) > self._supersedes_limit(p):   # the provider would answer 422 on every pass: said once, here, before anything is sent
            log.error("document.sync provider=%s id=%s edition replaces %d ids, over the limit of %d: nothing sent", p.name, want.id, len(want.doc.supersedes), self._supersedes_limit(p))
            return self._document_failed(p, want, "too_many_supersedes", before)
        try:
            res = p.ingest.put(want.doc, revision=revision)
        except IngestError as e:
            if e.status == 409 and not resolved:
                return self._resolve(p, want, e, before)
            raise
        doc = res.doc
        p.index_version = doc.index_version   # the read cache keys on it: what changed leaves the cache now
        if res.status == 202 or doc.state == "pending":
            self._sent(p, want)
            return self.wait(p, want, max(res.retry_after_s, doc.poll_after_ms / 1000), before, doc.index_version)
        if doc.state != "indexed" or doc.record_sha256 not in (None, want.doc.record_sha256) or doc.content_sha256 not in (None, want.doc.content_sha256):
            code = doc.error_code or "reply_mismatch"
            self.outbox.failed(want.id, p.name, "put", want.fingerprint, code, self.clock() + RETRY_DOCUMENT_S)
            self._line(p, want, "put", "failed", code, before, doc.index_version)
            return "failed"
        self._sent(p, want)
        self.outbox.synced(want.id, p.name, "put", want.fingerprint, doc.index_version)
        self._line(p, want, "put", "synced", "-", before, doc.index_version)
        return "synced"

    def _sent(self, p: RemoteProvider, want: Want) -> None:
        """The provider took this supersedes list for a keep edition: it is never sent a shorter one (E7), so the list is stored and resent whole."""
        if want.doc.keep_superseded:
            self.outbox.set_sent(want.id, p.name, want.doc.supersedes)

    def wait(self, p: RemoteProvider, want: Want, poll_s: float = 0.0, before: str = "-", after: str = "-") -> str:
        """An async provider has the record and has not finished it: look again later, and fail it once it has been pending for PENDING_MAX_S."""
        row = self.outbox.get(want.id, p.name)
        if row and row.state == FAILED and row.code == TIMEOUT_CODE and row.current("put", want.fingerprint) and row.next_at > self.clock():
            return "failed"   # given up on: looked at again when the hourly retry is due
        self.outbox.retry(want.id, p.name, "put", want.fingerprint, PENDING_CODE, self.clock() + max(1.0, poll_s))
        row = self.outbox.get(want.id, p.name)
        if row and row.since and self.clock() - row.since > PENDING_MAX_S:
            self.outbox.failed(want.id, p.name, "put", want.fingerprint, TIMEOUT_CODE, self.clock() + RETRY_DOCUMENT_S)
            self._line(p, want, "put", "failed", TIMEOUT_CODE, before, after)
            return "failed"
        self._line(p, want, "put", "pending", "-", before, after)
        return "pending"

    def _resolve(self, p: RemoteProvider, want: Want, e: IngestError, before: str) -> str:
        """A 409: read the document back and compare."""
        try:
            held = p.ingest.get(want.id)
        except IngestError as g:
            if g.code != "purged":
                raise
            self.outbox.failed(want.id, p.name, "put", want.fingerprint, "purged", self.clock() + RETRY_DOCUMENT_S, conflict=True)   # a purged id is never sent again: a person gives the edition a new id
            self._line(p, want, "put", "conflict", "purged", before)
            return "conflict"
        if held is None:
            return self._document_failed(p, want, e.code, before)
        if held.state == "withdrawn":
            self.outbox.failed(want.id, p.name, "put", want.fingerprint, "withdrawn", self.clock() + RETRY_DOCUMENT_S, conflict=True)
            self._line(p, want, "put", "conflict", "withdrawn", before, held.index_version)
            return "conflict"
        if held.content_sha256 == want.doc.content_sha256 and held.record_sha256 in (None, want.doc.record_sha256):
            self._sent(p, want)
            self.outbox.synced(want.id, p.name, "put", want.fingerprint, held.index_version)
            self._line(p, want, "put", "synced", e.code, before, held.index_version)
            return "synced"
        return self._put(p, want, held.revision + 1, before, resolved=True)   # the provider holds another record: one more revision, once

    def _delete(self, p: RemoteProvider, want: Want, unroute: bool, before: str) -> str:
        res: RemoteDoc = p.ingest.delete(want.id, reason="unrouted" if unroute else "withdrawn")
        p.index_version = res.index_version
        if res.state != ("unrouted" if unroute else "withdrawn"):
            return self._document_failed(p, want, "reply_mismatch", before)
        if unroute:   # not routed here any more: no record is kept, and the id may come back
            self.outbox.drop(want.id, p.name, res.index_version)
            self._line(p, want, "unroute", "synced", "-", before, res.index_version)
            return "synced"
        wiv = res.withdrawn_index_version or ""
        self.outbox.synced(want.id, p.name, "delete", "", res.index_version, wiv)
        self._line(p, want, "delete", "synced", "-" if wiv else "no_withdrawn_version", before, res.index_version)
        return "synced"

    def _document_failed(self, p: RemoteProvider, want: Want, code: str, before: str) -> str:
        self.outbox.failed(want.id, p.name, want.op, want.fingerprint, code, self.clock() + RETRY_DOCUMENT_S)
        self._line(p, want, want.op, "failed", code, before)
        return "failed"

    def _failed(self, p: RemoteProvider, want: Want, action: Action, e: IngestError) -> str:
        before = p.index_version or "-"
        if e.kind == "document" and action.op != "unroute" and e.code == "invalid" and e.field == "supersedes" and want.doc and want.doc.keep_superseded:
            # a target the list shows indexed that the provider cannot link yet (list lag, E4): tried again next tick, not in an hour, and for PENDING_MAX_S at most
            if self.outbox.gave_up(want.id, p.name, want.op, want.fingerprint):
                self._line(p, want, action.op, "conflict", e.code, before)
                return "conflict"
            row = self.outbox.get(want.id, p.name)
            self.outbox.retry(want.id, p.name, want.op, want.fingerprint, WAITING_CODE, self.clock() + self.backoff(row.attempts if row else 0, 0.0))
            if (row := self.outbox.get(want.id, p.name)) and row.since and self.clock() - row.since > PENDING_MAX_S:
                self.outbox.failed(want.id, p.name, want.op, want.fingerprint, WAITING_TIMEOUT_CODE, self.clock() + RETRY_DOCUMENT_S, conflict=True)
                log.error("document.sync provider=%s id=%s result=conflict code=%s: the provider keeps refusing its history; a person decides", p.name, want.id, WAITING_TIMEOUT_CODE)
                self._line(p, want, action.op, "conflict", e.code, before)
                return "conflict"
            self._line(p, want, action.op, "retry", e.code, before)
            return "pending"
        if e.kind == "document" and action.op != "unroute":
            self.outbox.failed(want.id, p.name, want.op, want.fingerprint, e.code, self.clock() + RETRY_DOCUMENT_S, conflict=e.code in CONFLICTS)
            self._line(p, want, action.op, "conflict" if e.code in CONFLICTS else "failed", e.code, before)
            return "conflict" if e.code in CONFLICTS else "failed"
        row = self.outbox.get(want.id, p.name)
        self.fault(p, e)
        if action.op != "unroute":   # an unroute leaves no record: the next tick plans it again
            self.outbox.retry(want.id, p.name, want.op, want.fingerprint, e.code, self.clock() + self.backoff(row.attempts if row else 0, e.retry_after_s))
        self._line(p, want, action.op, "retry", e.code, before)
        return "pending"
