"""The check at upload (contract I5): a draft a routed provider would refuse is turned away before a human spends an approval on it.

The cheap limits the provider declares are checked here without a call; everything else is the provider's own dry run, which stores nothing.
The provider's id pattern is not compiled here: it is a provider-supplied regular expression, and its dry run answers it. A provider that
cannot answer (down, credentials, no write client) leaves the draft unchecked: the upload stands and the approval is sent later."""
import logging

from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.ingest_wire import Doc, WireError
from synapse.knowledge.sync.desired import draft_want
from synapse.knowledge.sync.engine import SyncEngine

log = logging.getLogger("synapse.knowledge.sync")
REASONS = {"too_large": "provider too large", "label_not_allowed": "provider label"}   # anything else a provider refuses: "provider refused"
GENERIC = "provider refused"


def _local(doc: Doc, caps: dict) -> str | None:
    limits = caps.get("limits") if isinstance(caps.get("limits"), dict) else {}
    if isinstance(reserved := limits.get("reserved_ids"), list) and doc.id in reserved:
        return GENERIC
    if type(cap := limits.get("max_document_bytes")) is int and len(doc.text.encode("utf-8")) > cap:
        return REASONS["too_large"]
    if isinstance(allowed := caps.get("ingest_labels"), list) and not set(doc.labels) <= set(allowed):
        return REASONS["label_not_allowed"]
    return None


def check_draft(engine: SyncEngine, doc_id: str) -> str | None:
    """The fixed reason a routed provider would refuse the draft, or None. Never raises for a provider's answer."""
    try:
        want = draft_want(engine.store, doc_id)
    except (ValueError, OSError, UnicodeDecodeError, WireError):
        return None   # the store's own checks passed it: a file this module cannot read is not the provider's refusal
    for p in engine.chain(want):
        if p.takes_documents() is not True or not p.write_breaker.allow():
            continue
        if reason := _local(want.doc, p.caps):
            log.info("document.sync provider=%s id=%s dry_run=refused code=%s", p.name, doc_id, reason)
            return reason
        try:
            p.ingest.put(want.doc, dry_run=True)
        except IngestError as e:
            if e.kind == "document":
                log.info("document.sync provider=%s id=%s dry_run=refused code=%s", p.name, doc_id, e.code)
                return REASONS.get(e.code, GENERIC)
            engine.sender.fault(p, e)
    return None
