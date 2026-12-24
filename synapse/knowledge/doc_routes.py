"""The document routes: list, read, upload a draft, approve, withdraw, reject. The write bearer only (gates.WriteGate)."""
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.concurrency import run_in_threadpool

from synapse.knowledge.answerlog import db_path
from synapse.knowledge.docstore import DocRefused, DocStore
from synapse.knowledge.domain_pack import TagSet
from synapse.knowledge.sync.chain import GENESIS
from synapse.knowledge.sync.dryrun import check_draft
from synapse.knowledge.sync.engine import SyncEngine
from synapse.knowledge.sync.purge import PurgeEngine
from synapse.knowledge.sync.status import DocSync

log = logging.getLogger("synapse.knowledge")
DEFAULT_DOCS = Path(__file__).resolve().parents[2] / "seed" / "sample-bank" / "knowledge" / "docs"


class UploadBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    filename: Annotated[str, StringConstraints(max_length=120)]
    content_b64: str   # the body cap bounds it; docstore checks the decoded size
    audience: Literal["public", "verified"]
    tags: TagSet = []   # a set from the closed list
    format: Literal["okf_v2"] | None = None   # taken only while a live provider entry offers it (GroundRouter.offers); the document itself is stored as any other


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    approved_by: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{1,40}$")]
    supersedes: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,40}$")] | None = None   # an approved upload this draft replaces


class AckBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    upto: int = Field(ge=0, le=2**62)


class WithdrawBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    withdrawn_by: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{1,40}$")]


def store_dirs() -> tuple[Path, Path, Path, Path]:
    """(the bank's own documents, drafts, approved uploads, withdrawn ones); the last three sit in the data volume beside the answer log."""
    data = db_path().parent
    return (Path(os.environ.get("KNOWLEDGE_DOCS") or DEFAULT_DOCS), Path(os.environ.get("KNOWLEDGE_DRAFTS") or data / "drafts"),
            Path(os.environ.get("KNOWLEDGE_APPROVED") or data / "approved"), Path(os.environ.get("KNOWLEDGE_WITHDRAWN") or data / "withdrawn"))


def add_document_routes(app: FastAPI, docstore: DocStore, sync: SyncEngine | None = None, purge: PurgeEngine | None = None,
                        offers: Callable[[str], Awaitable[bool]] | None = None) -> None:
    """`sync`: the provider sync engine. Without one every document reports sync "none". `purge`: a purged document reads status "purged" with its purged_at.
    `offers`: whether an ingest format is on offer now; without it no format is."""
    def refused(e: DocRefused) -> JSONResponse:
        code = 404 if e.reason == "not found" else 503 if e.reason in ("write failed", "rollback failed") else 422
        return JSONResponse({"detail": e.reason}, status_code=code)

    def synced(row: dict, states: dict[str, DocSync], stamps: dict[str, str]) -> dict:
        """The row with its trip to the providers: a draft or the bank's own document is not sent from here."""
        tracked = row.get("status") in ("approved", "withdrawn") and not row.get("builtin")
        row = row | {"sync": asdict(states.get(row["id"]) or DocSync("none")) if tracked else asdict(DocSync("none"))}
        stamp = stamps.get(row["id"]) if row.get("status") == "withdrawn" else None
        return row | {"status": "purged", "purged_at": stamp} if stamp else row

    def stamps() -> dict[str, str]:
        return purge.ledger.purged_at() if purge else {}

    def states() -> dict[str, DocSync]:
        return sync.status() if sync else {}

    @app.get("/documents")
    def list_documents():
        current, purged = states(), stamps()
        return {"documents": [synced(row, current, purged) for row in docstore.list()], "reconciler": sync.reconciler_status() if sync else {}}

    @app.get("/documents/_sync/log")   # "_" is not in a document id, so no id can shadow this route
    def sync_log(after: int | None = Query(None, ge=0), limit: int = Query(100, ge=1, le=200), verify: bool = False):
        """The audit trail of terminal sync outcomes (docs/tech/ground-provider.md): from the console's acknowledged cursor unless `after` is given."""
        if not sync:
            return {"events": [], "prev_seq": 0, "prev_hash": GENESIS}
        events, prev_seq, prev_hash = sync.outbox.events_after(sync.outbox.acked() if after is None else after, limit)
        return {"events": events, "prev_seq": prev_seq, "prev_hash": prev_hash, **({"chain_ok": sync.outbox.verify_events()} if verify else {})}

    @app.post("/documents/_sync/ack")
    def ack_sync_log(body: AckBody):
        if sync and not sync.outbox.ack(body.upto):
            return JSONResponse({"detail": "ack_past_newest"}, status_code=409)   # one bad ack would skip every future event
        return {"acked": body.upto}

    @app.get("/documents/{doc_id}")
    def get_document(doc_id: str):
        try:
            return synced(docstore.get(doc_id), states(), stamps())
        except DocRefused as e:
            return refused(e)

    @app.post("/documents")
    async def upload_document(body: UploadBody):
        if body.format and not (offers and await offers(body.format)):   # fail closed: capabilities fetched again where due; unknown or stale refuse it
            log.info("document upload refused reason=okf unavailable")
            return refused(DocRefused("okf unavailable"))
        return await run_in_threadpool(store_upload, body)   # the parse and the store block: off the event loop, as a plain route was

    def store_upload(body: UploadBody):
        try:
            out = docstore.upload(body.filename, body.content_b64, body.audience, date.today(), tuple(body.tags))
        except DocRefused as e:
            log.info("document upload refused reason=%s", e.reason)
            return refused(e)
        if sync and (reason := check_draft(sync, out["id"])):   # a provider would refuse it: nothing is kept for a human to approve
            docstore.reject(out["id"])
            log.info("document upload refused reason=%s id=%s", reason, out["id"])
            return refused(DocRefused(reason))
        log.info("document uploaded id=%s sha=%s bytes=%d", out["id"], out["upload_sha256"], out["upload_bytes"])
        return synced(out, {}, {})

    @app.post("/documents/{doc_id}/approve")
    def approve_document(doc_id: str, body: ApproveBody):
        ids = [doc_id, *([body.supersedes] if body.supersedes else [])]
        try:
            with docstore.lock:   # the local move commits and its pending row is written together; no provider is called while the lock is held
                out = docstore.approve(doc_id, body.approved_by, body.supersedes)
                if sync:
                    sync.note(ids)
        except DocRefused as e:
            if e.reason == "rollback failed":   # the edition is complete on disk but a folder sync failed and the old file could not move back
                log.error("document edition rollback failed id=%s supersedes=%s", doc_id, body.supersedes)   # both matched to file names by the store
            else:
                log.info("document approve refused reason=%s", e.reason)   # no id: a path parameter is the caller's text
            return refused(e)
        if sync:
            sync.attempt(ids)   # time-boxed: a slow provider leaves the answer "pending" and a worker finishes
        log.info("document approved id=%s by=%s%s", out["id"], body.approved_by, f" supersedes={body.supersedes}" if body.supersedes else "")
        return synced(out, states(), {})

    @app.post("/documents/{doc_id}/withdraw")
    def withdraw_document(doc_id: str, body: WithdrawBody):
        try:
            with docstore.lock:
                out = docstore.withdraw(doc_id, body.withdrawn_by)
                if sync:
                    sync.note([doc_id])
        except DocRefused as e:
            if e.reason == "rollback failed":   # a folder sync failed and the file could not move back: it stays withdrawn
                log.error("document withdraw rollback failed id=%s", doc_id)   # the store matched the id to a file name: not free text
            else:
                log.info("document withdraw refused reason=%s", e.reason)   # no id: a path parameter is the caller's text
            return refused(e)
        if sync:
            sync.attempt([doc_id])
        log.info("document withdrawn id=%s by=%s", out["id"], body.withdrawn_by)
        return synced(out, states(), {})

    @app.delete("/documents/{doc_id}")
    def reject_document(doc_id: str):
        try:
            docstore.reject(doc_id)
        except DocRefused as e:
            return refused(e)
        return {"rejected": True}
