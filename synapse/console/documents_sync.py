"""The console's audit rows for document sync (contract v0.3 I8: the host writes a document.sync row per document and provider).

Two sources, both ids, a fixed state word and a fixed code, never document text:
- audit_sync: right after approve or withdraw, what the knowledge service reported at that moment (often "pending").
- drain_once: the terminal outcomes the knowledge service logs when a retry or the reconciler finishes the job, long after the request. Each one
  becomes a row that says when a delivery or a verified withdrawal reached which provider (and at which index version). The service keeps the chained
  log and the console's cursor; the console acknowledges only what it has written, so a crash writes a row twice (its seq tells which), never none."""
import asyncio
import json
import logging

import httpx
from pydantic import ValidationError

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


async def drain_once(client: httpx.AsyncClient, audit: AuditWriter) -> int:
    """Write an audit row for each unacknowledged sync event, then acknowledge them. Returns how many rows it wrote."""
    resp = await client.get("/documents/sync-log", params={"limit": PAGE})
    resp.raise_for_status()
    try:
        events = SyncLog.model_validate(resp.json()).events
    except (ValueError, ValidationError):
        log.warning(json.dumps({"event": "documents_sync_log_shape"}))
        return 0
    written = 0
    try:
        for e in events:
            resource = f"document:{e.doc_id}:{e.provider}:{e.op}:{e.sha or '-'}:{e.withdrawn_index_version or e.index_version or '-'}:{e.seq}:{e.hash[:16]}"
            await asyncio.to_thread(audit.write, ACTOR, "document.sync", resource, "failure" if e.result == "failed" else "success", reason=EVENT_REASONS[e.result])
            written += 1
    finally:
        if written:   # whatever was written is acknowledged, even when a later row failed
            (await client.post("/documents/sync-log/ack", json={"upto": events[written - 1].seq})).raise_for_status()
    return written


async def drain_forever(client: httpx.AsyncClient, audit: AuditWriter, interval_s: float = INTERVAL_S) -> None:
    """Every interval_s, and at once when events are waiting. A failure is logged by type and the loop goes on."""
    while True:
        try:
            while await drain_once(client, audit) == PAGE:
                pass
        except Exception as e:  # noqa: BLE001 - the knowledge service or the audit file being down is retried, never fatal
            log.warning(json.dumps({"event": "documents_sync_drain_failed", "error_type": type(e).__name__}))
        await asyncio.sleep(interval_s)
