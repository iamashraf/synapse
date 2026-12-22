"""The console's audit rows for document sync (contract v0.3 I8: the host writes a document.sync row per document and provider).

Two sources, both ids, a fixed state word and a fixed code, never document text:
- audit_sync: right after approve or withdraw, what the knowledge service reported at that moment (often "pending").
- drain_once: the terminal outcomes the knowledge service logs when a retry or the reconciler finishes the job, long after the request. Each one
  becomes a row that says when a delivery or a verified withdrawal reached which provider (and at which index version). The service keeps the chained
  log and the console's cursor; the console acknowledges only what it has written, so a crash writes a row twice (its seq tells which), never none.

The console checks the log before it trusts it: the numbers must run on without a gap and each hash must link to the one before. A gap or a
rewrite stops the drain (nothing written, nothing acknowledged), logs an error and shows a banner on the documents list until the console restarts."""
import asyncio
import json
import logging

import httpx
from pydantic import ValidationError

from synapse.knowledge.sync.chain import chain_hash

from .audit import AuditWriter
from .auth import Subject, audit_off
from .documents_models import SyncLog
from .errors import ApiError

log = logging.getLogger("synapse.console")
SYNC_REASONS = {"synced": "synced", "pending": "sync_pending", "failed": "sync_failed", "read_only": "read_only"}
OUTCOMES = {"synced": "success", "pending": "pending", "failed": "failure", "read_only": "success"}   # a pending sync is never recorded as a success
EVENT_REASONS = {"delivered": "synced", "withdrawn_verified": "withdrawn", "unrouted": "synced", "failed": "sync_failed"}
ACTOR = "knowledge-sync"
PAGE = 100
INTERVAL_S = 60.0


async def audit_sync(ctx, who: Subject, doc_id: str, out: dict) -> None:
    """One row per provider for the sync the knowledge service reported: ids, a state word and a fixed code. A row that cannot be written is
    logged and the answer stands: the action's own rows are already written, and the sync log has the terminal outcome."""
    for p in out["sync"]["providers"]:
        try:
            await audit_off(ctx, who.user.staff_id, "document.sync", f"document:{doc_id}:{p['provider']}", OUTCOMES[p["state"]], SYNC_REASONS[p["state"]])
        except ApiError:
            log.warning(json.dumps({"event": "documents_sync_audit_failed"}))


class Drain:
    """What the console knows of the sync log between passes: the last acknowledged event (seq, hash) and whether the log has been found broken."""

    def __init__(self) -> None:
        self.last: tuple[int, str] | None = None
        self.broken = False

    @property
    def state(self) -> str:
        return "broken" if self.broken else "ok"

    def check(self, log_: SyncLog) -> bool:
        """True when the log continues from where this console left off, without a gap, and every hash links to the one before."""
        if self.last is not None and (log_.prev_seq, log_.prev_hash) != self.last:
            return False
        n, prev = log_.prev_seq, log_.prev_hash
        for e in log_.events:
            n += 1
            if e.seq != n or e.hash != chain_hash(prev, e.model_dump()):
                return False
            prev = e.hash
        return True


async def drain_once(client: httpx.AsyncClient, audit: AuditWriter, drain: Drain | None = None) -> int:
    """Write an audit row for each unacknowledged sync event, then acknowledge them. Returns how many rows it wrote. A log with a gap or a
    rewritten link writes nothing and acknowledges nothing: it marks the drain broken."""
    drain = drain or Drain()
    if drain.broken:
        log.error(json.dumps({"event": "documents_sync_log_broken", "state": "refused"}))
        return 0
    resp = await client.get("/documents/_sync/log", params={"limit": PAGE})
    resp.raise_for_status()
    try:
        sync_log = SyncLog.model_validate(resp.json())
    except (ValueError, ValidationError):
        log.warning(json.dumps({"event": "documents_sync_log_shape"}))
        return 0
    if not drain.check(sync_log):
        drain.broken = True
        log.error(json.dumps({"event": "documents_sync_log_broken", "state": "detected", "after_seq": sync_log.prev_seq}))
        return 0
    events = sync_log.events
    written = 0
    try:
        for e in events:
            resource = f"document:{e.doc_id}:{e.provider}:{e.op}:{e.sha or '-'}:{e.withdrawn_index_version or e.index_version or '-'}:{e.seq}:{e.hash[:16]}"
            await asyncio.to_thread(audit.write, ACTOR, "document.sync", resource, "failure" if e.result == "failed" else "success", reason=EVENT_REASONS[e.result])
            written += 1
    finally:
        if written:   # whatever was written is acknowledged, even when a later row failed
            try:
                (await client.post("/documents/_sync/ack", json={"upto": events[written - 1].seq})).raise_for_status()
            except Exception:
                drain.last = None   # the service may have applied the ack even though the answer was lost: take the next anchor from it, never call that a rewrite
                raise
            drain.last = (events[written - 1].seq, events[written - 1].hash)
    return written


async def drain_forever(client: httpx.AsyncClient, audit: AuditWriter, drain: Drain, interval_s: float = INTERVAL_S) -> None:
    """Every interval_s, and at once when events are waiting. A failure is logged by type and the loop goes on."""
    while True:
        try:
            while await drain_once(client, audit, drain) == PAGE:
                pass
        except Exception as e:  # noqa: BLE001 - the knowledge service or the audit file being down is retried, never fatal
            log.warning(json.dumps({"event": "documents_sync_drain_failed", "error_type": type(e).__name__}))
        await asyncio.sleep(interval_s)
