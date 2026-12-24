"""The purge worker: one pass over the ledger's provider rows. It sends a purge with the same request id until a GET shows every store at least hidden, follows the
stores to erased, and reads every purged id back at every provider, since a restore from a backup can bring one back. One provider down holds nobody else, and a
provider whose capabilities are not loaded yet is skipped for the pass, never classed as a manual step."""
import logging
from dataclasses import replace
from datetime import UTC, datetime

from synapse.knowledge.ground.ingest_client import BODY_CODES, IngestError
from synapse.knowledge.ground.ingest_wire import RemoteDoc
from synapse.knowledge.ground.purge_client import PurgeClient
from synapse.knowledge.ground.purge_wire import Receipt
from synapse.knowledge.ground.router import GroundRouter, RemoteProvider
from synapse.knowledge.sync.purge_ledger import (
    COMPLETE,
    FAILED,
    HOST,
    MANUAL,
    PENDING,
    VERIFIED,
    PurgeLedger,
    Row,
)
from synapse.knowledge.sync.send import backoff

log = logging.getLogger("synapse.knowledge.sync")
REAPPEAR_S = 300.0   # a purged id is read back at a provider this often. shortcut: one GET per purged id and provider; past a few hundred ids, read the list instead
VERIFIED_POLL_S = 3600.0   # only the backups are still hidden: nothing a pass does speeds that up, so look once an hour (or at backups_expire_on, if sooner)
RETRY_FAILED_S = 3600.0   # a refusal is tried again in an hour, in case the provider's rules changed; a person is told by the failed row
RECHECK_S = 60.0   # a provider that answers current_edition has the id live again (a restore): the reconciler's withdraw goes first, then the purge
OVERDUE_GRACE_S = 3600.0   # a provider that declares purge_complete_days 0 is not late one second after the request
UNSEEN_SHA = "0" * 64   # the hash for an id the provider never held, and for a withdrawn record that shows no hash
REREAD = frozenset({"sha_mismatch", "current_edition"})   # the provider's record is not the one the hash was read from: read it again before the next try
HELD_BY_ANOTHER = frozenset({"purged", "purge_conflict"})   # the provider already holds a purge for this id: its receipt is the proof


def supports_purge(p: RemoteProvider) -> bool:
    supports = (p.caps or {}).get("supports")
    return isinstance(supports, dict) and supports.get("purge") is True


def limit(p: RemoteProvider, key: str) -> int | None:
    limits = (p.caps or {}).get("limits")
    v = limits.get(key) if isinstance(limits, dict) else None
    return v if type(v) is int and v >= 0 else None


def live_again(held) -> bool:
    """The provider serves the id as a current record: neither withdrawn nor a replaced edition kept as history."""
    return isinstance(held, RemoteDoc) and held.state != "withdrawn" and not (held.state == "indexed" and held.superseded_by)


def read_sha(held: RemoteDoc | None) -> tuple[str, str]:
    """(the hash to send, an audit note). A record with a hash is checked against it. No record, or a withdrawn one that shows no hash (a tombstone at citesearch, or an old
    one at citemind), is sent UNSEEN_SHA: the providers take any 64 hex for that case, and the note says the hash was not checked. A kept edition with no hash is
    checked by the provider, so zeros would be refused for ever: it is an error here."""
    if held is None:
        return UNSEEN_SHA, ""
    if held.record_sha256:
        return held.record_sha256, ""
    if held.state != "withdrawn":
        raise IngestError("no_record_hash")
    return UNSEEN_SHA, "sha_unchecked"


def is_overdue(row: Row, p: RemoteProvider | None, now: float) -> bool:
    """Past the provider's own purge_complete_days, and not complete. Any legal deadline is the owner's to set, not ours."""
    days = limit(p, "purge_complete_days") if p else None
    return days is not None and row.state not in (COMPLETE, MANUAL) and now - row.requested_at > days * 86400 + OVERDUE_GRACE_S


class PurgeWorker:
    def __init__(self, clients: dict[str, PurgeClient], ledger: PurgeLedger, router: GroundRouter, rng, clock):
        self.clients, self.ledger, self.router, self.rng, self.clock = clients, ledger, router, rng, clock
        self._credential: set[str] = set()   # providers whose credential fault was reported: cleared by their next good call

    def tick(self) -> None:
        """One pass over every row that is due. Never raises for a provider's answer."""
        for name, client in self.clients.items():
            p = self.router.providers.get(name)
            if p is None or p.caps is None or not supports_purge(p):
                continue
            for row in self.ledger.rows(provider=name):
                try:
                    self._advance(p, client, row)
                except IngestError as e:
                    self._error(p, client, row, e)
                except Exception as e:  # noqa: BLE001 - a bug here must not stop the other providers' rows
                    log.error("document.purge pass failed provider=%s type=%s", name, type(e).__name__)
            for row in self.ledger.rows(provider=name):
                self._overdue(p, row)
        self._unserved()

    def _unserved(self) -> None:
        """A row whose provider has no purge client any more (the secret file was removed, or the provider renamed) is never advanced: say so, once."""
        for row in self.ledger.rows():
            if row.provider not in self.clients and row.state not in (COMPLETE, MANUAL) and row.provider != HOST and not self.ledger.has_event(row, "no_client"):
                log.error("document.purge provider=%s id=%s result=no_client: the purge is not complete and nothing sends it", row.provider, row.doc_id)
                self.ledger.note(row, "no_client")

    def _advance(self, p: RemoteProvider, client: PurgeClient, row: Row) -> None:
        now = self.clock()
        if row.state == MANUAL or row.next_at > now:
            return
        if row.state in (PENDING, FAILED):
            if not row.expected_sha:   # unread (the provider was down at the request, or the id came back, or the provider lost it): read the record first
                held = client.state(row.doc_id)
                if isinstance(held, Receipt):   # the provider already holds the purge
                    return self._record(p, row, held)
                if live_again(held):   # the reconciler's withdraw goes first: no purge is sent for a live record
                    self.ledger.update(row, FAILED, "current_edition", next_at=now + RECHECK_S, attempts=True)   # as the provider's refusal would have left it, without the send
                    return
                sha, note = read_sha(held)
                if not self.ledger.update(row, row.state, row.code, sha=sha):   # kept before the POST: a failed send must not read and note it again
                    return
                row = replace(row, expected_sha=sha)
                if note:
                    log.warning("document.purge provider=%s id=%s note=%s: the provider shows no record hash, so none was checked", p.name, row.doc_id, note)
                    self.ledger.note(row, note)
            res = client.purge(row.doc_id, purge_request_id=row.purge_request_id, expected_record_sha256=row.expected_sha, reason=row.reason, dry_run=False,
                               audit_id=row.audit_id, approved_by=row.approved_by)
            self._credential.discard(p.name)
            self._record(p, row, res.receipt, sent=True)
        elif row.state == VERIFIED or now - row.checked_at >= REAPPEAR_S:
            self._verify(p, client, row)

    def _wait(self, receipt: Receipt, state: str) -> float:
        """Seconds to the next look. Stores that are still moving: every pass. Only the backups hidden: once an hour, or at backups_expire_on if that comes first."""
        if state == COMPLETE:
            return REAPPEAR_S
        if state == PENDING or any(s == "hidden" for n, s in receipt.stores if n != "backups"):
            return 0.0
        try:
            until = datetime.fromisoformat(receipt.backups_expire_on or "").replace(tzinfo=UTC).timestamp() - self.clock()
        except ValueError:
            return VERIFIED_POLL_S
        return min(VERIFIED_POLL_S, until) if until > 0 else VERIFIED_POLL_S

    def _record(self, p: RemoteProvider, row: Row, receipt: Receipt, *, sent: bool = False) -> None:
        if sent and receipt.purge_id != row.purge_id:   # the purge this request made: its index version is the new one. A read back or a repeat must not set it back
            p.index_version = receipt.index_version   # the read cache keys on it: the purged text leaves it now
        state = COMPLETE if receipt.complete else VERIFIED if receipt.verified else PENDING
        self.ledger.update(row, state, "", next_at=self.clock() + self._wait(receipt, state), checked=True, receipt=receipt)
        log.info("document.purge provider=%s id=%s result=%s index_version=%s", p.name, row.doc_id, state, receipt.index_version)

    def _verify(self, p: RemoteProvider, client: PurgeClient, row: Row) -> None:
        held, now = client.state(row.doc_id), self.clock()
        if isinstance(held, Receipt):
            state = COMPLETE if held.complete else VERIFIED if held.verified else PENDING
            if held.stores != tuple(sorted(row.stores.items())) or row.state != state:
                self._record(p, row, held)
            else:   # nothing changed: only the next look moves, and no event is written
                self.ledger.update(row, state, row.code, next_at=now + self._wait(held, state), checked=True)
        elif isinstance(held, RemoteDoc):   # a purged id answers 200: a restore from a backup brought it back
            log.error("document.purge provider=%s id=%s result=reappeared state=%s: purging again", p.name, row.doc_id, held.state)
            self.ledger.update(row, PENDING, "reappeared", next_at=now + RECHECK_S, attempts=True, event="reappeared", sha="")
        else:   # a 404: the provider lost its tombstone, so a late PUT could land. Send the purge again at once; an unknown id takes the zero hash
            log.error("document.purge provider=%s id=%s result=unknown_after_purge: the provider lost its record of the purge; purging again", p.name, row.doc_id)
            self.ledger.update(row, PENDING, "unknown_after_purge", next_at=now, attempts=True, event="unknown_after_purge", sha="")

    def _error(self, p: RemoteProvider, client: PurgeClient, row: Row, e: IngestError) -> None:
        now, sha = self.clock(), "" if e.code in REREAD else None
        if e.code in HELD_BY_ANOTHER and self._adopt(p, client, row, e):
            return
        if e.code == "too_large":
            log.error("document.purge provider=%s id=%s result=too_large: the provider cannot take another tombstone", row.provider, row.doc_id)
        if e.code in BODY_CODES and not self.ledger.has_event(row, "bad_reply"):
            log.error("document.purge provider=%s id=%s result=bad_reply code=%s: the provider's reply broke the contract; retrying", row.provider, row.doc_id, e.code)
            self.ledger.note(row, "bad_reply", e.code)
        if e.kind == "document":
            self.ledger.update(row, FAILED, e.code, next_at=now + (RECHECK_S if e.code == "current_edition" else RETRY_FAILED_S), attempts=True, sha=sha)
        else:
            if e.kind == "credential" and row.provider not in self._credential:
                self._credential.add(row.provider)
                log.error("document.purge provider=%s refused our purge credentials code=%s: purges wait until this is fixed", row.provider, e.code)
            self.ledger.update(row, PENDING if row.state in (PENDING, FAILED) else row.state, e.code, next_at=now + backoff(row.attempts, self.rng, e.retry_after_s),
                               attempts=True, sha=sha)
        (log.error if e.kind == "config" else log.info)("document.purge provider=%s id=%s result=retry code=%s", row.provider, row.doc_id, e.code)

    def _adopt(self, p: RemoteProvider, client: PurgeClient, row: Row, e: IngestError) -> bool:
        """409 purged or purge_conflict: the provider already holds a purge for this id, under another request. Its 410 receipt is the proof, so take it."""
        try:
            held = client.state(row.doc_id)
        except IngestError:
            return False
        if not isinstance(held, Receipt):
            return False
        log.warning("document.purge provider=%s id=%s code=%s purge_id=%s: the provider holds this purge under another request; adopting its receipt", p.name, row.doc_id, e.code, held.purge_id)
        self._record(p, row, held)
        return True

    def _overdue(self, p: RemoteProvider, row: Row) -> None:
        """An alarm, once per row (the event is the memory, so a restart does not repeat it), when a purge is not complete past the provider's own window."""
        if is_overdue(row, p, self.clock()) and not self.ledger.has_event(row, "overdue"):
            log.error("document.purge provider=%s id=%s result=overdue days=%s: the purge is not complete", p.name, row.doc_id, limit(p, "purge_complete_days"))
            self.ledger.note(row, "overdue")
